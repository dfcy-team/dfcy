import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from apps.influencers.target_invites import binding, combined_counts, fetch


def test_repeated_pages_and_recipient_in_two_invites():
    def request(path, query, body):
        if body:
            assert body["search_param"] == {"keyword_type": "PRODUCT_ID", "keyword": "55"}
            if body["collaboration_status"] != "VALID":
                return {"target_collaborations": []}
            return {"target_collaborations": [
                {"id": str(i), "create_time": i} for i in (1, 2, 2, 3, 4)
            ], "total_count": 4}
        return {"target_collaboration": {
            "products": [{"id": "55"}], "creator_invited_count": 1,
            "creators": [{"creator_open_id": "same", "username": "test"}],
        }}

    assert list(fetch(request, "55", 2, 3)) == [(2, {"same": "test"}), (3, {"same": "test"})]


@pytest.mark.parametrize("payload", [
    {"target_collaborations": [], "total_count": 1},
    {"target_collaborations": [], "next_page_token": "same"},
])
def test_partial_page_not_zero(payload):
    with pytest.raises(ValueError):
        list(fetch(lambda *args: payload, "55", 1, 2))


def test_only_feishu_messages(tmp_path, monkeypatch):
    task = SimpleNamespace(tenant_id=1, pk=2, task_no="A", store_id=4, external_product_id="55",
                           status="in_progress", is_deleted=False, dispatch_time=datetime.now(timezone.utc))
    ledger = dict(invite=500, message=714, total=1214, pending=0, running=0)
    monkeypatch.setenv("OUTREACH_SEND_DB", str(tmp_path / "ledger"))
    assert combined_counts(task, ledger)["total"] is None
    row = dict(binding=binding(task), invite=12, recipients=10, matched=3)
    (tmp_path / "target-invites-1.json").write_text(json.dumps(
        dict(tenant=1, captured="stamp", results={"2": row})))
    assert combined_counts(task, ledger)["total"] == 726
    assert combined_counts(task, None)["total"] is None
    task.store_id = 5
    assert combined_counts(task, ledger)["invite"] is None
