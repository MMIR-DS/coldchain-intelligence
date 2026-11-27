#!/usr/bin/env python3
"""Fail closed when default secrets are used outside DEMO_MODE=1."""
from __future__ import annotations

import os
import sys

DEFAULTS = {
    "POSTGRES_PASSWORD": {
        "coldchain_dev",
        "coldchain_dev_change_me",
        "replace_with_a_unique_postgres_password",
        "",
    },
    "GRAFANA_PASSWORD": {
        "admin",
        "replace_with_a_unique_grafana_password",
        "",
    },
    "N8N_PASSWORD": {"admin", ""},
}


def main() -> int:
    if os.environ.get("DEMO_MODE", "").lower() in ("1", "true", "yes"):
        print("DEMO_MODE=1 — default secrets allowed for local demo only")
        return 0
    bad = []
    for key, defaults in DEFAULTS.items():
        val = os.environ.get(key, "")
        if val in defaults:
            bad.append(key)
    if bad:
        print(
            "Refusing to start with default secrets for:",
            ", ".join(bad),
            file=sys.stderr,
        )
        print("Set strong values or export DEMO_MODE=1 for local-only demos.", file=sys.stderr)
        return 2
    print("Secret checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
