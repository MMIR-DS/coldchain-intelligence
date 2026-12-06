"""Opt-in periodic retention runner.

Scheduled mode is dry-run by default. Deletion requires the explicit
RETENTION_APPLY_ENABLED=true setting and the Compose maintenance profile.
The first run is delayed to allow an operator to review the setup.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger("retention_scheduler")


def _positive_seconds(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer number of seconds") from exc
    if value < 1:
        raise ValueError(f"{name} must be at least one second")
    return value


def build_retention_command() -> list[str]:
    script = Path(__file__).with_name("retention_maintenance.py")
    command = [sys.executable, str(script)]
    enabled = os.getenv("RETENTION_APPLY_ENABLED", "false").strip().lower()
    if enabled in {"1", "true", "yes", "on"}:
        command.append("--apply")
    return command


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    interval = _positive_seconds("RETENTION_INTERVAL_SECONDS", 86400)
    delay = _positive_seconds("RETENTION_INITIAL_DELAY_SECONDS", 86400)
    command = build_retention_command()
    mode = "apply" if "--apply" in command else "dry_run"
    logger.info(
        "Scheduled retention enabled mode=%s initial_delay_s=%d interval_s=%d",
        mode, delay, interval,
    )
    try:
        while True:
            time.sleep(delay)
            result = subprocess.run(command, check=False)
            if result.returncode:
                logger.error("Retention run failed with exit code %d", result.returncode)
            else:
                logger.info("Retention run completed mode=%s", mode)
            delay = interval
    except KeyboardInterrupt:
        logger.info("Retention scheduler stopped")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
