"""Minimal versioned migration runner (SQLite-first).

Does not destroy data. Does not modify already-applied migration files.
PostgreSQL business DDL is separate: schema_business_postgres.sql.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import List, Optional

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def list_migration_files() -> List[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def applied_versions(conn: sqlite3.Connection) -> set:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     TEXT PRIMARY KEY,
            applied_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            description TEXT
        )
        """
    )
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {r[0] for r in rows}


def apply_pending(conn: sqlite3.Connection, *, business_schema: Optional[Path] = None) -> List[str]:
    """Apply pending migrations; optionally ensure business schema script runs once."""
    done = []
    applied = applied_versions(conn)
    # Ensure business DDL (idempotent IF NOT EXISTS) before version markers that depend on it
    if business_schema and business_schema.exists():
        conn.executescript(business_schema.read_text(encoding="utf-8"))
        if "002_business_layer" not in applied:
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, description) VALUES (?, ?)",
                ("002_business_layer", "schema_business.sql applied"),
            )
            done.append("002_business_layer")
            applied = applied_versions(conn)

    for path in list_migration_files():
        version = path.stem  # e.g. 001_schema_migrations_table
        if version in applied:
            continue
        conn.executescript(path.read_text(encoding="utf-8"))
        # file may already insert into schema_migrations; ensure row exists
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, description) VALUES (?, ?)",
            (version, path.name),
        )
        done.append(version)
    return done


def migrate_sqlite(db_path: str) -> List[str]:
    root = Path(__file__).parent
    core = root / "schema.sql"
    biz = root / "schema_business.sql"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        if core.exists():
            conn.executescript(core.read_text(encoding="utf-8"))
        applied = apply_pending(conn, business_schema=biz if biz.exists() else None)
        conn.commit()
        return applied
    finally:
        conn.close()
