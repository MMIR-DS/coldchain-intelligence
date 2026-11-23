"""
Virtual clock for deterministic, fast simulation and correct event-time semantics.

All components that care about "now" for delay-on, stale detection, or KPI windows
should prefer VirtualClock.now() over datetime.now(timezone.utc) when a clock
is injected. Wall-clock is the default when no virtual clock is set.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Optional


class VirtualClock:
    """Controllable clock. Advance explicitly for deterministic tests and demos."""

    def __init__(self, start: Optional[datetime] = None) -> None:
        self._now = start or datetime.now(timezone.utc)
        if self._now.tzinfo is None:
            self._now = self._now.replace(tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def set(self, t: datetime) -> None:
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        self._now = t.astimezone(timezone.utc)

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now

    def advance_to(self, t: datetime) -> datetime:
        self.set(t)
        return self._now


# Module-level default (wall clock). Tests and demos may replace it.
_WALL = VirtualClock()


def get_clock() -> VirtualClock:
    return _WALL


def set_clock(clock: VirtualClock) -> None:
    global _WALL
    _WALL = clock


def reset_clock() -> None:
    global _WALL
    _WALL = VirtualClock()