"""Conservative, explicit retention maintenance.

Default invocation is a dry run. Apply deletions only with --apply.
Append-only business ledgers, message_identity, active work queues, failed
notifications, quarantine escalation records, and ground-truth evidence are
intentionally excluded from automatic deletion.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from database.factory import get_database
from shared.config import AppConfig


@dataclass(frozen=True)
class RetentionPolicy:
    table: str
    timestamp_column: str
    days: int
    where_sql: str = "1=1"
    hypertable: bool = False


def retention_policies() -> list[RetentionPolicy]:
    """Only transient/high-volume telemetry and completed operational rows."""
    return [
        RetentionPolicy("sensor_readings_validated", "event_timestamp", int(os.getenv("RETENTION_VALIDATED_DAYS", "180")), hypertable=True),
        RetentionPolicy("sensor_readings_raw", "event_timestamp", int(os.getenv("RETENTION_RAW_DAYS", "180")), hypertable=True),
        RetentionPolicy("data_quality_events", "detection_timestamp", int(os.getenv("RETENTION_QUALITY_DAYS", "365"))),
        RetentionPolicy("message_quarantine", "received_at", int(os.getenv("RETENTION_QUARANTINE_DAYS", "365"))),
        RetentionPolicy("ingestion_metrics", "bucket_start", int(os.getenv("RETENTION_METRICS_DAYS", "365"))),
        RetentionPolicy("alarm_events", "event_timestamp", int(os.getenv("RETENTION_ALARM_EVENTS_DAYS", "730"))),
        RetentionPolicy("notification_outbox", "created_at", int(os.getenv("RETENTION_SENT_NOTIFICATIONS_DAYS", "180")), "status='sent'"),
        RetentionPolicy("alarm_eval_outbox", "created_at", int(os.getenv("RETENTION_DONE_ALARM_EVAL_DAYS", "30")), "status='done'"),
        RetentionPolicy("ingestion_retry_queue", "created_at", int(os.getenv("RETENTION_DONE_RETRIES_DAYS", "30")), "status='done'"),
    ]


def _is_postgres(db) -> bool:
    return hasattr(db, "_pg_sql")


def _count_candidates(db, policy: RetentionPolicy, cutoff: str) -> int:
    rows = db.query(
        f"SELECT COUNT(*) AS n FROM {policy.table} WHERE {policy.timestamp_column} < ? AND ({policy.where_sql})",
        (cutoff,),
    )
    return int(rows[0]["n"] or 0)


def _delete_batches(db, policy: RetentionPolicy, cutoff: str, batch_size: int, use_timescale_chunks: bool) -> int:
    if _is_postgres(db) and policy.hypertable and use_timescale_chunks:
        cutoff_dt = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT drop_chunks(%s::regclass, older_than => %s)",
                    (policy.table, cutoff_dt),
                )
                cur.fetchall()
        return 0  # caller calculates the exact row delta

    deleted = 0
    while True:
        if _is_postgres(db):
            sql = (
                f"DELETE FROM {policy.table} WHERE ctid IN ("
                f"SELECT ctid FROM {policy.table} WHERE {policy.timestamp_column} < %s "
                f"AND ({policy.where_sql}) ORDER BY {policy.timestamp_column} LIMIT %s)"
            )
            with db.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, (cutoff, batch_size))
                    count = max(0, cur.rowcount)
        else:
            sql = (
                f"DELETE FROM {policy.table} WHERE rowid IN ("
                f"SELECT rowid FROM {policy.table} WHERE {policy.timestamp_column} < ? "
                f"AND ({policy.where_sql}) ORDER BY {policy.timestamp_column} LIMIT ?)"
            )
            with db.connection() as conn:
                cur = conn.execute(sql, (cutoff, batch_size))
                count = max(0, cur.rowcount)
        deleted += count
        if count < batch_size:
            break
    return deleted


def run_retention(db, *, apply: bool = False, now: Optional[datetime] = None, batch_size: int = 1000) -> list[dict]:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    extension = False
    if _is_postgres(db):
        extension = bool(db.query("SELECT 1 AS ok FROM pg_extension WHERE extname='timescaledb'"))
    report = []
    for policy in retention_policies():
        if policy.days < 1:
            raise ValueError(f"Retention must be at least one day: {policy.table}")
        cutoff_dt = now - timedelta(days=policy.days)
        cutoff = cutoff_dt.isoformat().replace("+00:00", "Z")
        before = _count_candidates(db, policy, cutoff)
        deleted = 0
        if apply and before:
            _delete_batches(db, policy, cutoff, batch_size, extension)
            after = _count_candidates(db, policy, cutoff)
            deleted = max(0, before - after)
        report.append({
            "table": policy.table,
            "retention_days": policy.days,
            "eligible_rows": before,
            "deleted_rows": deleted,
            "mode": "apply" if apply else "dry_run",
        })
    return report


def prune_gateway_buffer(path: str | Path, *, days: int = 7, apply: bool = False, now: Optional[datetime] = None, batch_size: int = 1000) -> dict:
    if days < 1:
        raise ValueError("Gateway buffer retention must be at least one day")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    db_path = Path(path)
    if not db_path.exists():
        return {"table": "gateway.pending_messages", "eligible_rows": 0, "deleted_rows": 0, "mode": "apply" if apply else "dry_run"}
    cutoff = ((now or datetime.now(timezone.utc)).astimezone(timezone.utc) - timedelta(days=days)).isoformat()
    with sqlite3.connect(db_path) as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending_messages'").fetchone()
        if not exists:
            return {"table": "gateway.pending_messages", "eligible_rows": 0, "deleted_rows": 0, "mode": "apply" if apply else "dry_run"}
        eligible = int(conn.execute(
            "SELECT COUNT(*) FROM pending_messages WHERE status='published' AND created_at < ?",
            (cutoff,),
        ).fetchone()[0])
        deleted = 0
        if apply:
            while True:
                cur = conn.execute(
                    """DELETE FROM pending_messages WHERE id IN (
                       SELECT id FROM pending_messages
                       WHERE status='published' AND created_at < ?
                       ORDER BY created_at LIMIT ?)""",
                    (cutoff, batch_size),
                )
                deleted += max(0, cur.rowcount)
                if cur.rowcount < batch_size:
                    break
            conn.commit()
    return {"table": "gateway.pending_messages", "eligible_rows": eligible, "deleted_rows": deleted, "mode": "apply" if apply else "dry_run"}


def prune_failed_spool(directory: str | Path, *, days: int = 90, apply: bool = False, now_epoch: Optional[float] = None) -> dict:
    if days < 1:
        raise ValueError("Failed spool retention must be at least one day")
    failed_dir = Path(directory) / "failed"
    if not failed_dir.exists():
        return {"table": "spool.failed_files", "eligible_rows": 0, "deleted_rows": 0, "mode": "apply" if apply else "dry_run"}
    now_epoch = now_epoch if now_epoch is not None else time.time()
    cutoff = now_epoch - days * 86400
    eligible = []
    for path in failed_dir.glob("*.json"):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            failed_at = float(item.get("failed_at", path.stat().st_mtime))
        except Exception:
            failed_at = path.stat().st_mtime
        if failed_at < cutoff:
            eligible.append(path)
    if apply:
        for path in eligible:
            path.unlink(missing_ok=True)
    return {"table": "spool.failed_files", "eligible_rows": len(eligible), "deleted_rows": len(eligible) if apply else 0, "mode": "apply" if apply else "dry_run"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="perform deletions; default is dry-run")
    parser.add_argument("--batch-size", type=int, default=1000)
    args = parser.parse_args()
    cfg = AppConfig()
    db = get_database(cfg)
    now = datetime.now(timezone.utc)
    report = run_retention(db, apply=args.apply, now=now, batch_size=args.batch_size)
    report.append(prune_gateway_buffer(cfg.gateway_buffer_path, days=int(os.getenv("RETENTION_GATEWAY_BUFFER_DAYS", "7")), apply=args.apply, now=now, batch_size=args.batch_size))
    report.append(prune_failed_spool(cfg.spool_dir, days=int(os.getenv("RETENTION_FAILED_SPOOL_DAYS", "90")), apply=args.apply, now_epoch=now.timestamp()))
    print(json.dumps({"mode": "apply" if args.apply else "dry_run", "results": report}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
