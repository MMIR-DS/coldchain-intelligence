"""Smoke: docker-compose.yml is syntactically valid when Docker is available."""

from __future__ import annotations

import shutil
import subprocess
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed")
def test_compose_config_validates():
    env = os.environ.copy()
    env["POSTGRES_PASSWORD"] = "integration-test-postgres-password"
    env["GRAFANA_PASSWORD"] = "integration-test-grafana-password"
    result = subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "config"],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert result.returncode == 0, result.stderr
