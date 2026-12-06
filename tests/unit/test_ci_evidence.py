from __future__ import annotations

from scripts.write_ci_evidence import build_summary


def test_ci_evidence_summarizes_unit_and_integration_junit(tmp_path, monkeypatch):
    unit = tmp_path / "unit.xml"
    integration = tmp_path / "integration.xml"
    unit.write_text(
        '<testsuites><testsuite tests="12" failures="1" errors="0" skipped="2"/></testsuites>',
        encoding="utf-8",
    )
    integration.write_text(
        '<testsuite tests="5" failures="0" errors="1" skipped="0"/>',
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    result = build_summary(unit, integration)
    assert result["git"]["sha"] == "abc123"
    assert result["totals"] == {"tests": 17, "failures": 1, "errors": 1, "skipped": 2}


def test_ci_evidence_marks_missing_report_unavailable(tmp_path):
    result = build_summary(tmp_path / "missing-unit.xml", tmp_path / "missing-integration.xml")
    assert result["suites"]["unit_and_reliability"]["available"] is False
    assert result["totals"]["tests"] == 0
