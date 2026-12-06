"""Generate a machine-readable test summary from pytest JUnit XML reports."""
from __future__ import annotations

import argparse
import json
import os
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def summarize_junit(path: str | Path) -> dict[str, Any]:
    report = Path(path)
    if not report.exists():
        return {"available": False, "tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    root = ET.parse(report).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall(".//testsuite"))
    return {
        "available": True,
        "tests": sum(int(s.attrib.get("tests", 0)) for s in suites),
        "failures": sum(int(s.attrib.get("failures", 0)) for s in suites),
        "errors": sum(int(s.attrib.get("errors", 0)) for s in suites),
        "skipped": sum(int(s.attrib.get("skipped", 0)) for s in suites),
    }


def build_summary(unit_path: str | Path, integration_path: str | Path) -> dict[str, Any]:
    unit = summarize_junit(unit_path)
    integration = summarize_junit(integration_path)
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git": {
            "sha": os.getenv("GITHUB_SHA"),
            "ref": os.getenv("GITHUB_REF"),
            "run_id": os.getenv("GITHUB_RUN_ID"),
            "run_number": os.getenv("GITHUB_RUN_NUMBER"),
        },
        "suites": {"unit_and_reliability": unit, "integration": integration},
        "totals": {
            key: unit[key] + integration[key]
            for key in ("tests", "failures", "errors", "skipped")
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unit", default="unit-results.xml")
    parser.add_argument("--integration", default="integration-results.xml")
    parser.add_argument("--output", default="ci-evidence.json")
    args = parser.parse_args()
    summary = build_summary(args.unit, args.integration)
    Path(args.output).write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
