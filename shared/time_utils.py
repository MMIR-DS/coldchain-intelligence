"""Timestamp helpers that accept ISO strings or datetime (SQLite vs Postgres)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional, Union


def parse_ts(value: Any) -> Optional[datetime]:
    """
    Normalize DB / JSON timestamps to timezone-aware UTC datetime.

    Accepts:
      - datetime (naive treated as UTC)
      - ISO strings with Z or +00:00
      - unix epoch int/float
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    if isinstance(value, str):
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    return None


def to_iso_z(value: Union[datetime, str, None]) -> Optional[str]:
    dt = parse_ts(value) if not isinstance(value, datetime) else parse_ts(value)
    if dt is None:
        return None
    return dt.isoformat().replace("+00:00", "Z")
