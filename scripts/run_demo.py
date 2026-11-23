#!/usr/bin/env python3
"""
ColdChain Intelligence – End-to-end demonstration runner.

Transport and database are selected via environment:

  Local (default):
    USE_INPROCESS_BUS=true   (or unset)
    no COLDCHAIN_DB_URL      → SQLite + in-process bus

  Integration (Docker / real infra):
    USE_INPROCESS_BUS=false
    COLDCHAIN_DB_URL=postgresql://...
    MQTT_HOST=mosquitto
    → TimescaleDB + Mosquitto via Paho

  --require-integration forces real backends and fails hard if unavailable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.config import CONFIG
from shared.message_bus import get_bus, reset_bus
from shared.logging_utils import setup_logger
from shared.virtual_clock import VirtualClock, set_clock, reset_clock
from shared.mqtt_client import create_transport
from simulator.sensor_simulator import ColdChainSimulator, FaultType
from virtual_zigbee.adapter import VirtualZigbeeAdapter
from gateway.edge_gateway import EdgeGateway
from ingestion.service import IngestionService
from alarm_engine.engine import AlarmEngine
from analytics.kpi_engine import KPIEngine
from database.factory import get_database, backend_name, DatabaseConfigurationError

logger = setup_logger("demo")


def _set_thresholds(db, delay_on: int, stale_s: int = 20) -> None:
    """Dialect-aware threshold update for SQLite and Postgres backends."""
    name = backend_name(db)
    if name == "PostgresDatabase":
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE alarm_threshold_versions SET delay_on_s=%s, stale_s=%s",
                    (delay_on, stale_s),
                )
    else:
        with db.connection() as conn:
            conn.execute(
                "UPDATE alarm_threshold_versions SET delay_on_s=?, stale_s=?",
                (delay_on, stale_s),
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="ColdChain Intelligence Demo")
    parser.add_argument("--duration", type=float, default=90.0, help="Simulated seconds")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--interval", type=float, default=2.0, help="Sampling interval (sim time)")
    parser.add_argument("--delay-on", type=int, default=10, help="Alarm delay-on seconds")
    parser.add_argument(
        "--require-integration",
        action="store_true",
        help="Fail if Postgres URL / real MQTT are not available (no silent fallback)",
    )
    args = parser.parse_args()

    CONFIG.random_seed = args.seed
    CONFIG.sampling_interval_s = args.interval

    # Honour env for integration mode
    if args.require_integration:
        os.environ.setdefault("USE_INPROCESS_BUS", "false")
        CONFIG.use_inprocess_bus = False

    require_pg = args.require_integration or bool(
        os.environ.get("COLDCHAIN_DB_URL", "").startswith(("postgresql://", "postgres://"))
    )

    reset_bus()
    reset_clock()
    clock = VirtualClock(datetime(2026, 11, 5, 10, 0, 0, tzinfo=timezone.utc))
    set_clock(clock)

    # Only wipe SQLite files in local mode
    if not require_pg:
        db_path = Path(CONFIG.sqlite_db_path)
        if db_path.exists():
            db_path.unlink()
        buf_path = Path(CONFIG.gateway_buffer_path)
        if buf_path.exists():
            buf_path.unlink()

    # --- Database via factory (no silent fallback when Postgres requested) ---
    try:
        db = get_database(CONFIG, require_postgres=require_pg)
    except DatabaseConfigurationError as exc:
        logger.error("Database backend unavailable: %s", exc)
        print(f"FATAL: {exc}", file=sys.stderr)
        return 2

    # --- Transport via factory ---
    if CONFIG.use_inprocess_bus and not args.require_integration:
        transport = get_bus()
        transport_name = "InProcessMessageBus"
    else:
        try:
            transport = create_transport(CONFIG)
            transport_name = type(transport).__name__
        except Exception as exc:
            if args.require_integration:
                print(f"FATAL: MQTT transport required but failed: {exc}", file=sys.stderr)
                return 2
            logger.error("MQTT transport failed (%s); refusing silent fallback in unclear mode", exc)
            print(f"FATAL: MQTT transport failed: {exc}", file=sys.stderr)
            return 2

    print("=" * 60)
    print("  ColdChain Intelligence – Demo Run")
    print("=" * 60)
    print(f"  Database backend : {backend_name(db)}")
    print(f"  Transport        : {transport_name}")
    print(f"  Seed / Interval / Delay-on : {args.seed} / {args.interval}s / {args.delay_on}s")
    print(f"  Duration (sim time)        : {args.duration}s")
    print(f"  Require integration        : {args.require_integration}")
    print("=" * 60)

    _set_thresholds(db, args.delay_on, stale_s=20)

    gateway = EdgeGateway(CONFIG, transport)
    gateway.start_background_replay(interval_s=2.0)
    alarm_engine = AlarmEngine(CONFIG, db)
    alarm_engine.recover_state()
    # Alarm runs only after successful persist inside ingestion (P1-05)
    ingestion = IngestionService(CONFIG, db, transport, alarm_engine=alarm_engine)
    ingestion.start()
    adapter = VirtualZigbeeAdapter(CONFIG)

    def on_message(env):
        clock.advance_to(env.event_timestamp)
        env = adapter.handle_reading(env)
        gateway.receive(env)

    simulator = ColdChainSimulator(CONFIG, on_message=on_message)

    scenario = sorted([
        {
            "at_s": 15,
            "device_id": "zone1-sensor-a",
            "fault": "excursion_high",
            "duration_s": 50,
            "severity": "critical",
            "expected_alarm": "high_temperature",
            "notes": "Door left open simulation",
        },
        {
            "at_s": 35,
            "device_id": "zone2-sensor-b",
            "fault": "invalid_reading",
            "duration_s": 30,
            "severity": "medium",
            "expected_alarm": "invalid_measurement",
        },
        {
            "at_s": 20,
            "device_id": "zone3-sensor-a",
            "fault": "disconnection",
            "duration_s": 50,
            "severity": "high",
            "expected_alarm": "stale_sensor",
            "notes": "Detected via stale scan; needs age>stale + delay-on while offline",
        },
    ], key=lambda s: s["at_s"])

    simulator.scenario_id = f"sim-{int(time.time())}"
    all_msgs = []
    elapsed = 0.0
    next_script_idx = 0
    interval = args.interval
    tracked_identity = None

    while elapsed < args.duration:
        while next_script_idx < len(scenario):
            step = scenario[next_script_idx]
            if elapsed >= step.get("at_s", 0):
                simulator.inject_fault(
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

        clock.advance(interval)
        msgs = []
        for state in simulator.sensors.values():
            msg = simulator._compute_reading(state, clock.now())
            if msg is not None:
                msgs.append(msg)
                if tracked_identity is None and msg.device_id == "zone1-sensor-a":
                    tracked_identity = msg.logical_identity
                on_message(msg)
        all_msgs.extend(msgs)

        if int(elapsed) % 5 == 0:
            alarm_engine.scan_stale_devices(as_of=clock.now())

        elapsed += interval

    simulator._persist_ground_truth()
    gt_dicts = [g.to_dict() for g in simulator.get_ground_truth()]
    db.insert_ground_truth(gt_dicts)
    alarm_engine.scan_stale_devices(as_of=clock.now())
    ingestion.process_alarm_outbox(limit=500)

    kpi = KPIEngine(CONFIG, db, sampling_interval_s=args.interval, stale_threshold_s=20.0)
    # KPI window matches demo duration (P1-03), not a fixed 1 hour
    window_h = max(args.duration / 3600.0, args.interval / 3600.0)
    report = kpi.compute_all(window_hours=window_h)

    # Evidence: prove one logical_identity landed in the DB
    identity_proof = None
    if tracked_identity:
        rows = db.query(
            "SELECT logical_identity, device_id, event_timestamp FROM sensor_readings_raw "
            "WHERE logical_identity = ? LIMIT 1",
            (tracked_identity,),
        )
        if rows:
            identity_proof = dict(rows[0]) if hasattr(rows[0], "keys") else {
                "logical_identity": rows[0][0] if not isinstance(rows[0], dict) else rows[0].get("logical_identity")
            }

    print("\n--- Pipeline Stats ---")
    print(f"  Simulator messages : {len(all_msgs)}")
    print(f"  Gateway stats      : {gateway.get_stats()}")
    print(f"  Raw readings       : {db.count_raw()}")
    print(f"  Validated readings : {db.count_validated()}")
    print(f"  Quarantine         : {db.count_quarantine()}")
    print(f"  Active/pending alarms: {len(alarm_engine.get_active_alarms())}")
    print(f"  Tracked identity   : {tracked_identity}")
    print(f"  Identity in DB     : {identity_proof is not None}")
    if identity_proof:
        print(f"  Identity row       : {identity_proof}")

    print("\n--- KPI Snapshot ---")
    print(json.dumps(report, indent=2, default=str))

    print("\n--- Alarms ---")
    for a in alarm_engine.get_active_alarms():
        print(f"  {a['alarm_key']} state={a['state']} value={a['last_value']}")

    print("\n--- Ground Truth ---")
    for g in gt_dicts:
        print(f"  {g['fault_type']} on {g['device_id']} -> expected {g['expected_alarm_condition']}")

    print("\n--- Alarm Performance ---")
    print(json.dumps(report.get("alarm_performance"), indent=2))

    gateway.stop()
    ingestion.stop()
    if hasattr(transport, "disconnect"):
        try:
            transport.disconnect()
        except Exception:
            pass

    report_path = Path(CONFIG.data_dir) / "demo_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "backend": backend_name(db),
                "transport": transport_name,
                "pipeline": {
                    "messages": len(all_msgs),
                    "gateway": gateway.get_stats(),
                    "raw": db.count_raw(),
                    "validated": db.count_validated(),
                    "quarantine": db.count_quarantine(),
                },
                "tracked_identity": tracked_identity,
                "identity_in_db": identity_proof is not None,
                "identity_row": identity_proof,
                "kpis": report,
                "ground_truth": gt_dicts,
                "alarms": alarm_engine.get_active_alarms(),
            },
            f,
            indent=2,
            default=str,
        )
    print(f"\nDemo report written to {report_path}")
    print("Demo completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
