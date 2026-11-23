#!/usr/bin/env python3
"""Quick health snapshot for local or configured backends."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from database.factory import get_database, backend_name, DatabaseConfigurationError
from shared.config import CONFIG
from shared.message_bus import get_bus
from shared.local_spool import LocalSpool


def main() -> int:
    print("ColdChain health check")
    print(f"  USE_INPROCESS_BUS={CONFIG.use_inprocess_bus}")
    print(f"  COLDCHAIN_DB_URL set={bool(os.environ.get('COLDCHAIN_DB_URL'))}")
    try:
        db = get_database(CONFIG)
        print(f"  DB backend: {backend_name(db)}")
        print(
            f"  raw={db.count_raw()} validated={db.count_validated()} "
            f"quarantine={db.count_quarantine()}"
        )
    except DatabaseConfigurationError as exc:
        print(f"  DB ERROR: {exc}")
        return 1
    except Exception as exc:
        print(f"  DB ERROR: {exc}")
        return 1

    bus = get_bus()
    print(f"  In-process bus connected={bus.is_connected} stats={bus.get_stats()}")
    spool = LocalSpool(str(getattr(CONFIG, "spool_dir", "/tmp/coldchain_data/ingestion_spool")))
    print(f"  spool_dir={spool.dir} failed_count={spool.failed_count()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
