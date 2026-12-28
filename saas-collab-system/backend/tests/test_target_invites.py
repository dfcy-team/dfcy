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


def test_completed_cutoff_binding(tmp_path, monkeypatch):
    end = datetime(2026, 12, 16, tzinfo=timezone.utc)
    task = SimpleNamespace(tenant_id=1, pk=2, task_no="A", store_id=4, external_product_id="55",
                           status="completed", is_deleted=False, dispatch_time=end, started_at=end, finalized_at=end)
    ledger = dict(invite=500, message=8, total=508, pending=0, running=0)
    monkeypatch.setenv("OUTREACH_SEND_DB", str(tmp_path / "ledger"))
    row = dict(binding=binding(task), invite=4, recipients=4, matched=0)
    (tmp_path / "target-invites-1.json").write_text(json.dumps(
        dict(tenant=1, captured="stamp", results={"2": row})))
    assert combined_counts(task, ledger)["total"] == 12
    task.finalized_at = end.replace(day=17)
    assert combined_counts(task, ledger)["total"] is None
    task.started_at = end.replace(month=11)
    assert combined_counts(task, ledger) == ledger


def test_dispatch_ownership(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "operations" / "target-invites"))
    from dispatch_owner import attribute

    def task(no, hour):
        return [no, "s", "55", f"2026-12-01T{hour}:00:00+08:00", None, "in_progress", "", 1, 1, None]

    tasks = [task("a", 10), task("b", 12)]
    created = datetime.fromisoformat("2026-12-01T12:00:00+08:00").timestamp() * 1000
    row = {"店铺名": "s", "商品ID": "55", "商品ID2": None, "创建时间": created, "是否运行完成": "是"}
    detail = ["a,b", "多任务重叠", "s", "55", None, "", 2, "714", 714, "是", "r"]
    ledger = [(1, 1, "b", "55", "", "", None, None, 1, 0)]
    def run():
        return attribute(tasks, [(1, "r", row)], [detail], ledger, {"b"})
    assert run()[0][0][7:] == (714, 0, 0)
    row["创建时间"] -= 1
    assert run()[0] == ledger
    tasks[1] = task("b", 10)
    assert run()[0] == ledger
    tasks[1] = task("b", "09")
    row["创建时间"] = datetime.fromisoformat("2026-12-01T01:00:00+08:00").timestamp()*1000
    assert run()[0][0][7:] == (714, 0, 0)


def test_beijing_midnight_and_dispatch_ownership():
    from apps.influencers.target_invites import day_start, distribute

    def stamp(value):
        return datetime.fromisoformat(value + "+08:00").astimezone(timezone.utc)

    first = SimpleNamespace(pk=727, dispatch_time=stamp("2026-12-23T14:32:47"), status="in_progress")
    second = SimpleNamespace(pk=728, dispatch_time=stamp("2026-12-23T17:01:00"), status="completed",
                             finalized_at=stamp("2026-12-23T19:00:00"))
    start = stamp("2026-12-23T00:00:00")
    assert day_start(first) == start
    events = [(start.timestamp()-1, 1), (start.timestamp(), 2),
              (stamp("2026-12-23T02:41:16").timestamp(), 3),
              (second.dispatch_time.timestamp(), 4), (second.finalized_at.timestamp(), 5)]
    out = distribute([second, first], events, stamp("2026-12-24T12:00:00"))
    assert out == {727: events[1:3], 728: events[3:]}
    assert not distribute([second], [(second.finalized_at.timestamp()+1, 6)], second.finalized_at)
