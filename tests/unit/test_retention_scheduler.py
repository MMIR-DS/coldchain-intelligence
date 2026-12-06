from __future__ import annotations

import pytest

from scripts.retention_scheduler import _positive_seconds, build_retention_command


def test_retention_scheduler_defaults_to_dry_run(monkeypatch):
    monkeypatch.delenv("RETENTION_APPLY_ENABLED", raising=False)
    assert "--apply" not in build_retention_command()


def test_retention_scheduler_requires_explicit_apply_opt_in(monkeypatch):
    monkeypatch.setenv("RETENTION_APPLY_ENABLED", "true")
    assert build_retention_command()[-1] == "--apply"


@pytest.mark.parametrize("value", ["0", "-1", "invalid"])
def test_retention_scheduler_rejects_invalid_intervals(monkeypatch, value):
    monkeypatch.setenv("RETENTION_INTERVAL_SECONDS", value)
    with pytest.raises(ValueError, match="RETENTION_INTERVAL_SECONDS"):
        _positive_seconds("RETENTION_INTERVAL_SECONDS", 86400)
