import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_notification_template_only_claims_pending_rows_and_uses_claimed_item_ids():
    workflow = json.loads(
        (ROOT / "n8n" / "workflows" / "alarm_notification.json").read_text(
            encoding="utf-8"
        )
    )
    nodes = {node["name"]: node for node in workflow["nodes"]}

    claim_query = nodes["Claim Pending Notifications"]["parameters"]["query"]
    assert "status='pending'" in claim_query
    assert "claimed" in claim_query
    assert "15 minutes" in claim_query
    assert "OR (status = 'claimed'" not in claim_query
    assert "FOR UPDATE SKIP LOCKED" in claim_query

    pending_condition = nodes["Has Pending?"]["parameters"]["conditions"]["number"][0]
    assert pending_condition["operation"] == "larger"
    assert pending_condition["value2"] == 0

    claimed_row_id = "$('Claim Pending Notifications').item.json.id"
    mark_sent_query = nodes["Mark Sent"]["parameters"]["query"]
    retry_query = nodes["Schedule Retry"]["parameters"]["query"]
    assert claimed_row_id in mark_sent_query
    assert claimed_row_id in retry_query
    assert "AND status='claimed'" in mark_sent_query
    assert "AND status='claimed'" in retry_query
