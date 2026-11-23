from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import shared.local_spool as spool_mod
from shared.local_spool import LocalSpool, SpoolCapacityError


def test_hard_capacity_refuses_write(tmp_path, monkeypatch):
    monkeypatch.setattr(spool_mod, "MAX_SPOOL_FILES", 2)
    s = LocalSpool(str(tmp_path / "spool"))
    s.write({"a": 1})
    s.write({"a": 2})
    with pytest.raises(SpoolCapacityError):
        s.write({"a": 3})
