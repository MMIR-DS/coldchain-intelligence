"""Multi-minute outage simulation with injectable clock; redrive_failed."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.local_spool import LocalSpool, MAX_SPOOL_AGE_S


class FakeClock:
    def __init__(self, t0: float = 1_000_000.0) -> None:
        self.t = t0

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_due_filename_ordering_stops_at_future(tmp_path):
    clock = FakeClock()
    spool = LocalSpool(str(tmp_path / "spool"), now_fn=clock.now)
    past = spool.write({"id": 1}, next_attempt_at=clock.now() - 10)
    future = spool.write({"id": 2}, next_attempt_at=clock.now() + 3600)
    due = spool.list_due_files(limit=10)
    assert past in due
    assert future not in due


def test_outage_backoff_then_due_after_advance(tmp_path):
    clock = FakeClock()
    spool = LocalSpool(str(tmp_path / "spool"), now_fn=clock.now)
    path = spool.write({"sensor": "a"}, attempts=0)
    item = spool.read(path)
    assert item is not None
    spool.requeue_or_fail(path, item, "db down")
    # after first failure, next attempt ~15s later
    files = spool.list_files()
    assert len(files) == 1
    assert spool.list_due_files(limit=5) == []
    clock.advance(16)
    due = spool.list_due_files(limit=5)
    assert len(due) == 1


def test_max_age_sends_to_failed(tmp_path):
    clock = FakeClock()
    spool = LocalSpool(str(tmp_path / "spool"), now_fn=clock.now)
    path = spool.write({"sensor": "b"}, attempts=0)
    item = spool.read(path)
    clock.advance(MAX_SPOOL_AGE_S + 1)
    spool.requeue_or_fail(path, item, "still down")
    assert spool.failed_count() >= 1
    assert spool.list_files() == []


def test_redrive_failed_resets_attempts(tmp_path):
    clock = FakeClock()
    spool = LocalSpool(str(tmp_path / "spool"), now_fn=clock.now)
    path = spool.write({"sensor": "c"}, attempts=0)
    item = spool.read(path)
    # force fail via max attempts
    item["attempts"] = 11
    spool.requeue_or_fail(path, item, "give up")
    assert spool.failed_count() == 1
    n = spool.redrive_failed(dry_run=False)
    assert n == 1
    assert spool.failed_count() == 0
    due = spool.list_due_files(limit=5)
    assert len(due) == 1
    revived = spool.read(due[0])
    assert revived is not None
    assert revived["attempts"] == 0
