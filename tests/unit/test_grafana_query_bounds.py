import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DASHBOARDS = ROOT / "grafana" / "dashboards"


def test_historical_grafana_queries_honor_dashboard_time_range():
    for path in DASHBOARDS.glob("*.json"):
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        for panel in dashboard.get("panels", []):
            for target in panel.get("targets", []):
                sql = target.get("rawSql", "")
                if not sql:
                    continue
                # Current-state panels are intentionally unbounded by time.
                if "FROM alarm_state" in sql or "FROM device_status" in sql:
                    continue
                historical_tables = (
                    "sensor_readings_raw", "sensor_readings_validated",
                    "alarm_events", "ground_truth_events", "ingestion_metrics",
                    "message_quarantine",
                )
                if any(f"FROM {table}" in sql for table in historical_tables):
                    assert "$__timeFilter(" in sql, f"{path.name}: {panel.get('title')}: {sql}"
