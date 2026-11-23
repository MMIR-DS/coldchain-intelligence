from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from database.migrate import migrate_sqlite, list_migration_files, apply_pending
from shared.config import AppConfig
from database.db import Database


def test_migration_files_exist():
    files = list_migration_files()
    assert any("001" in f.name for f in files)
    assert any("003" in f.name for f in files)


def test_migrate_sqlite_idempotent(tmp_path):
    db_path = str(tmp_path / "m.db")
    # minimal core tables for business FKs optional - migrate applies business schema
    first = migrate_sqlite(db_path)
    second = migrate_sqlite(db_path)
    assert second == []  # nothing pending
    conn = sqlite3.connect(db_path)
    versions = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    conn.close()
    assert "002_business_layer" in versions or "003_loss_verifications" in versions


def test_database_init_records_migrations(tmp_path):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp_path / "full.db")
    db = Database(cfg)
    rows = db.query("SELECT version FROM schema_migrations")
    versions = {r["version"] for r in rows}
    assert len(versions) >= 1
