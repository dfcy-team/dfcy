from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock



from apps.influencers.management.commands import refresh_outreach_applications as m

NOW = datetime(2026, 12, 12, 21, 5, tzinfo=m.BJ)


def test_pending_cross_day_union():
    from apps.influencers.outreach_core import pending_summary
    start = NOW - timedelta(days=12)
    snapshots = [SimpleNamespace(business_date=(NOW - timedelta(days=i)).date(),
                                 applications=[("app", creator, None) for creator in ids])
                 for i, ids in enumerate([range(6), range(6, 13), range(12)])]
    summary = pending_summary(snapshots, start, NOW)
    assert summary["pending_lines"].splitlines()[0].split() == ["2026-12-12", "6", "人"]
    assert {k: summary[k] for k in ("pending_unique", "pending_days", "pending_expected_days")} == {
        "pending_unique": 13, "pending_days": 3, "pending_expected_days": 13,
    }
    assert pending_summary([], start, NOW)["pending_unique"] is None


def test_pending_only_reuses_snapshot(monkeypatch):
    t = SimpleNamespace(pk=7, tenant_id=1, started_at=NOW - timedelta(days=1))
    snapshots = Mock()
    snapshots.exists.side_effect = [False, True]
    snapshots.first.return_value.applications = [("a", "c", None)]
    query = Mock(return_value=snapshots)
    monkeypatch.setattr(m.OutreachCycleSnapshot.objects, "filter", query)
    monkeypatch.setattr(m, "active", Mock())
    call = Mock()
    monkeypatch.setattr(m, "call_command", call)
    assert m.refresh_product(t, Mock(), NOW, 2, "123", [t]) == ([7], 1)
    assert m.refresh_product(t, Mock(), NOW, 2, "123", [t]) == ([], 0)
    call.assert_called_once()
    assert call.call_args.kwargs["pending_daily"] is True
    assert query.call_args.kwargs["product_id"] == "123"
    assert query.call_args.kwargs["cycle_started_at"] == t.started_at
