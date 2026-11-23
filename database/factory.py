"""
Database factory.

- SQLite: default for unit tests and local demos.
- PostgreSQL/TimescaleDB: when COLDCHAIN_DB_URL is a postgres URL.

Integration rule:
  If COLDCHAIN_DB_URL is set to postgresql://..., connection failure is FATAL.
  There is no silent fallback to SQLite in that mode.
  SQLite is only used when no postgres URL is configured.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from shared.config import AppConfig, CONFIG
from shared.logging_utils import setup_logger

logger = setup_logger("database.factory")


class DatabaseConfigurationError(RuntimeError):
    """Raised when a requested backend cannot be initialised."""


def get_database(
    config: Optional[AppConfig] = None,
    *,
    require_postgres: bool = False,
) -> Any:
    """
    Return a database handle.

    Env:
      COLDCHAIN_DB_URL=postgresql://user:pass@host:5432/coldchain
      COLDCHAIN_DB=/path/to.sqlite

    require_postgres=True  → must use Postgres; never falls back.
    """
    cfg = config or CONFIG
    url = os.environ.get("COLDCHAIN_DB_URL", "").strip()
    wants_postgres = (
        require_postgres
        or url.startswith("postgresql://")
        or url.startswith("postgres://")
    )

    if wants_postgres:
        if not (url.startswith("postgresql://") or url.startswith("postgres://")):
            raise DatabaseConfigurationError(
                "PostgreSQL backend required but COLDCHAIN_DB_URL is missing or invalid. "
                "Set COLDCHAIN_DB_URL=postgresql://user:pass@host:5432/coldchain"
            )
        try:
            from database.postgres_db import PostgresDatabase

            logger.info("Using PostgreSQL/TimescaleDB backend: %s", _redact(url))
            return PostgresDatabase(url, cfg)
        except ImportError as exc:
            raise DatabaseConfigurationError(
                f"PostgreSQL backend required but psycopg2 is not installed: {exc}"
            ) from exc
        except Exception as exc:
            raise DatabaseConfigurationError(
                f"PostgreSQL connection failed (no SQLite fallback in integration mode): {exc}"
            ) from exc

    from database.db import Database

    logger.info("Using SQLite backend: %s", cfg.sqlite_db_path)
    return Database(cfg)


def backend_name(db: Any) -> str:
    return type(db).__name__


def _redact(url: str) -> str:
    if "@" in url:
        return url.split("@", 1)[1]
    return url