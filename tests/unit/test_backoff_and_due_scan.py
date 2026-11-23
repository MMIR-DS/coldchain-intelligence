from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.backoff import retry_backoff_seconds
from shared.local_spool import LocalSpool


def test_shared_backoff_grows_and_caps():
    assert retry_backoff_seconds(1) == 30
    assert retry_backoff_seconds(2) == 60
    assert retry_backoff_seconds(3) == 120
    assert retry_backoff_seconds(10) == 900


def test_list_due_files_skips_future(tmp_path):
    spool = LocalSpool(str(tmp_path / "spool"))
    spool.write({"a": 1}, attempts=0, next_attempt_at=time.time() + 3600)
    due_path = spool.write({"b": 2}, attempts=0, next_attempt_at=time.time() - 1)
    due = spool.list_due_files(limit=10)
    assert len(due) == 1
    assert due[0] == due_path
