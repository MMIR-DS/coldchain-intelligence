"""Container health probe for the simulator integration image.

Checks writable persistent data storage and the configured transport/database.
It does not claim that a demo run or the entire Compose stack is healthy.
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path


def main() -> int:
    data_dir = Path(os.getenv("COLDCHAIN_DATA", "/data"))
    if not data_dir.is_dir() or not os.access(data_dir, os.W_OK):
        print(f"data directory unavailable or not writable: {data_dir}", file=sys.stderr)
        return 1

    if os.getenv("USE_INPROCESS_BUS", "false").lower() not in ("1", "true", "yes", "on"):
        host = os.getenv("MQTT_HOST", "localhost")
        port = int(os.getenv("MQTT_PORT", "1883"))
        try:
            with socket.create_connection((host, port), timeout=3):
                pass
        except OSError as exc:
            print(f"MQTT transport unavailable: {exc}", file=sys.stderr)
            return 1

    dsn = os.getenv("COLDCHAIN_DB_URL", "").strip()
    if dsn.startswith(("postgresql://", "postgres://")):
        try:
            import psycopg2
            with psycopg2.connect(dsn, connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    if cur.fetchone()[0] != 1:
                        return 1
        except Exception as exc:
            print(f"PostgreSQL unavailable: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
