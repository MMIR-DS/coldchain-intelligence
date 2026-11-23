#!/usr/bin/env python3
"""Re-drive ingestion spool + DB retry queue; optionally resurrect failed/ items."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.config import CONFIG
from database.factory import get_database
from ingestion.service import IngestionService


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--failed",
        action="store_true",
        help="Move failed/ items back to the active spool with attempts reset",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="With --failed, only count items that would be redriven",
    )
    args = parser.parse_args()

    db = get_database(CONFIG)
    svc = IngestionService(CONFIG, db)
    print(f"spool_dir={svc.spool.dir}")
    print(f"failed_count={svc.spool.failed_count()}")

    if args.failed:
        n = svc.spool.redrive_failed(dry_run=args.dry_run)
        print(f"redrive_failed_count={n} dry_run={args.dry_run}")

    processed = svc.process_retries(limit=getattr(CONFIG, "retry_batch_size", 50))
    print(f"processed_ok={processed}")
    print(f"failed_count_after={svc.spool.failed_count()}")
    try:
        print(f"db_retry_pending={db.count_retries('pending')}")
        print(f"db_retry_failed={db.count_retries('failed')}")
    except Exception as exc:
        print(f"db_retry_stats_error={exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
