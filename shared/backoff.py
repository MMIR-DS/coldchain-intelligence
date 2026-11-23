"""Shared operational backoff for retry queue and spool (wall-clock seconds)."""

from __future__ import annotations


def retry_backoff_seconds(attempts: int, *, base: int = 30, cap: int = 900) -> int:
    """Exponential backoff: base * 2^(attempts-1), capped.

    attempts is 1-based after the failed try.
    """
    return min(cap, base * (2 ** max(0, attempts - 1)))
