from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.influencers.management.commands import refresh_outreach_applications as m

NOW = datetime(2026, 12, 12, 21, 5, tzinfo=m.BJ)


def test_pending_cross_day_union():
    from apps.influencers.outreach_core import pending_summary
    start = NOW - timedelta(days=12)
    snapshots = [SimpleNamespace(business_date=(NOW - timedelta(days=i)).date(),
                                 applications=[("app", creator, None) for creator in ids])
                 for i, ids in enumerate([range(6), range(6, 13), range(12)])]
    assert pending_summary(snapshots, start, NOW) == {
        "pending_unique": 13, "pending_days": 3, "pending_expected_days": 13,
    }
    assert pending_summary([], start, NOW)["pending_unique"] is None


def task(pk=1):
    return SimpleNamespace(pk=pk, tenant_id=1, task_no=str(pk), started_at=NOW - timedelta(days=1),
                           store=SimpleNamespace(code="TK"), store_id=2, external_product_id="p")


def test_days_and_cycle():
    t = task()
    rows = [(NOW, "a"), (NOW, "a"), (t.started_at, "a"), (t.started_at - timedelta(seconds=1), "b")]
    entry = m.aggregate(t, rows, NOW)
    assert entry["report"]["people"] == "1"
    assert [line.split()[1] for line in entry["report"]["lines"].splitlines()] == ["1", "1"]
    saved = {m.key(t): entry}
    assert not m.due(t, saved, NOW)
    assert m.due(t, saved, NOW + timedelta(days=1))
    t.started_at += timedelta(seconds=1)
    assert m.due(t, saved, NOW)


def test_verify_pages():
    item = dict(id="1", creator=dict(creator_open_id="a"), product=dict(id="p"),
                create_time=int(NOW.timestamp()), status="REJECT_CANCELLED")
    page = dict(sample_applications=[item, item], total_count=1)
    assert m.collect(lambda _: page, "p", NOW) == ([(NOW, "a")], True)
    partial = m.aggregate(task(), [(NOW, "a")], NOW, False)["report"]
    assert "未核实" in partial["lines"] and "≥1" in partial["lines"]
    assert partial["people"] == "至少 1"
    for count in [2, None, -1]:
        with pytest.raises(ValueError):
            m.collect(lambda _: dict(page, total_count=count), "p", NOW)


def test_one_product_and_recheck(monkeypatch):
    first, second = task(), task(2)
    eligible = Mock()
    eligible.filter.return_value = [second]
    monkeypatch.setattr(m, "active", Mock(side_effect=[[first, second], eligible]))
    fetcher = Mock(return_value=lambda _: dict(sample_applications=[], total_count=0))
    monkeypatch.setattr(m, "fetcher", fetcher)
    monkeypatch.setattr(m, "publish", Mock())
    client = Mock()
    client.exists.return_value = False
    saved = {}
    assert m.refresh(first, client, NOW, saved) == "updated=[2]"
    assert list(saved) == ["1:2"]
    fetcher.assert_called_once()
    monkeypatch.setattr(m, "active", lambda *_: [first, second])
    client.set.return_value = False
    assert m.refresh(first, client, NOW, saved) == "idle"
    fetcher.assert_called_once()
