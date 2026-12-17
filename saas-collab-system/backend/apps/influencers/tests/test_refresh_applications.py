from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest



from apps.influencers.management.commands import refresh_outreach_applications as m

NOW = datetime(2026, 12, 12, 21, 5, tzinfo=m.BJ)


def task(pk=1):
    return SimpleNamespace(pk=pk, tenant_id=1, task_no=str(pk), started_at=NOW - timedelta(days=1),
                           store=SimpleNamespace(code="TK"), store_id=2, external_product_id="p",
                           status=m.OutreachTask.Status.IN_PROGRESS, finalized_at=None, is_deleted=False)


def test_pending_union_includes_prestart_and_deduplicates_orders_and_handles():
    from apps.influencers.outreach_core import pending_union
    t = task()
    rows = [(f"creator-{i}", f"user{i}", None, "PENDING") for i in range(6)]
    rows.extend([rows[0], ("creator-0", "old", "abc", "SHIPPED"), ("other", "other", "", "REJECT_CANCELLED")])
    snapshot = m.pending_snapshot(t, rows, NOW, True)
    samples = [(i, "tiktok", f"sample{i}", str(100 + i), "") for i in range(3)]
    assert pending_union(t, snapshot, samples)["people"] == 9
    samples[0] = (0, "tiktok", "renamed", "100", "abc")
    samples[1] = (1, "tiktok", "@USER1", "101", "")
    result = pending_union(t, snapshot, samples + samples)
    assert (result["pending"], result["overlap"], result["people"]) == (6, 2, 7)
    assert "user0" not in str(snapshot) and "creator-0" not in str(snapshot)
    assert pending_union(t, None, samples) is None
    t.store_id = 99
    assert pending_union(t, snapshot, samples) is None


def test_pending_from_before_start_and_window_counts_are_separate():
    from apps.influencers.outreach_core import pending_union
    t = task()
    items = [dict(id=str(i), product=dict(id="p"), creator=dict(creator_open_id=str(i)),
                  create_time=int((NOW - timedelta(days=days)).timestamp()), status=status)
             for i, (days, status) in enumerate([(3, "PENDING"), (0, "SHIPPED")])]
    observed = []
    rows, complete, _ = m.collect(lambda _: dict(total_count=2, sample_applications=items), "p", NOW,
                                  observations=observed)
    assert m.aggregate(t, rows, NOW)["report"]["people"] == "1"
    snapshot = m.pending_snapshot(t, observed, NOW, complete)
    assert pending_union(t, snapshot, [])["people"] == 1
    assert not pending_union(t, m.pending_snapshot(t, observed, NOW, False), [])["complete"]


def test_partial_history_rechecks_only_pending_and_keeps_order_links():
    from apps.influencers.outreach_core import pending_union
    t = task()
    item = dict(id="1", creator=dict(creator_open_id="a", username="new"), product=dict(id="p"),
                create_time=int((NOW - timedelta(days=10)).timestamp()), status="PENDING")
    fetch = SimpleNamespace(pending=Mock(return_value=dict(sample_applications=[item], total_count=1)))
    history = [("a", "old", "123", "SHIPPED"), ("b", "stale", None, "PENDING")]
    snapshot = m.current_pending(t, fetch, history, NOW, False)
    fetch.pending.assert_called_once_with(None)
    result = pending_union(t, snapshot, [(1, "tiktok", "renamed", "100", "123")])
    assert result["complete"] and result["pending"] == result["people"] == result["overlap"] == 1
    fetch.pending.reset_mock()
    assert m.current_pending(t, fetch, history, NOW, True)["complete"]
    fetch.pending.assert_not_called()
    item["status"] = "SHIPPED"
    assert not m.current_pending(t, fetch, history, NOW, False)["complete"]
    fetch.pending.side_effect = ValueError("unverified")
    assert not m.current_pending(t, fetch, history, NOW, False)["complete"]


def test_daily_growth_counts_only_first_day_in_beijing():
    t = task()
    t.started_at = NOW - timedelta(days=2)
    rows = [(NOW, "a"), (NOW, "b"), (t.started_at, "a"), (NOW, "b"),
            (t.started_at - timedelta(seconds=1), "c")]
    report = m.aggregate(t, rows, NOW)["report"]
    assert report["growth"] == [
        {"date": "2026-12-12", "cumulative": 2, "new": 1},
        {"date": "2026-12-11", "cumulative": 1, "new": 0},
        {"date": "2026-12-10", "cumulative": 1, "new": 1},
    ]
    assert m.daily_counts(report["lines"])["2026-12-12"] == 2
    assert all(r["new"] is None for r in m.aggregate(t, rows, NOW, False)["report"]["growth"])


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


def test_completed_window_and_stale_preview(tmp_path, monkeypatch):
    from apps.influencers import outreach_core

    monkeypatch.setattr(outreach_core, "__file__", str(tmp_path / "outreach_core.py"))
    monkeypatch.setattr(m, "FILE", tmp_path / "daily_applications.json")
    t = task()
    rows = [(t.started_at, "a"), (NOW, "a"), (NOW, "b"), (NOW + timedelta(seconds=1), "c")]
    saved = {m.key(t): m.aggregate(t, rows, NOW - timedelta(hours=1))}
    m.publish(saved)
    t.status = m.OutreachTask.Status.COMPLETED
    t.finalized_at = NOW
    assert m.due(t, saved, NOW)
    assert outreach_core.daily_applications(t)["awaiting_final"]
    later = NOW + timedelta(days=2)
    partial = m.aggregate(t, rows, later, False)
    assert m.due(t, {m.key(t): partial}, later)
    final = m.aggregate(t, rows, later)
    assert final["report"]["people"] == "2"
    assert final["report"]["end"] == str(NOW)[:19]
    assert len(final["report"]["lines"].splitlines()) == 2
    saved[m.key(t)] = final
    m.publish(saved)
    assert not m.due(t, saved, later)
    assert not outreach_core.daily_applications(t)["awaiting_final"]
    t.finalized_at -= timedelta(seconds=1)
    assert m.due(t, saved, later)
    assert outreach_core.daily_applications(t) is None
    t.status, t.finalized_at = m.OutreachTask.Status.IN_PROGRESS, None
    assert outreach_core.daily_applications(t) is None
    assert m.due(t, saved, NOW)


@pytest.mark.django_db
def test_november_boundary_and_status(monkeypatch):
    from django.db.models import QuerySet
    from apps.influencers.tests.test_creation_boundaries import _records, _task

    _, user, store, creator = _records("november-cutoff")
    monkeypatch.setattr(m, "filter_queryset", lambda actor, tasks, permission: tasks)
    start = datetime(2026, 11, 1, tzinfo=m.BJ)
    allowed = []
    for state, beginning, end, eligible in [
        ("completed", start, NOW, True), ("in_progress", start, None, True),
        ("in_progress", start - timedelta(days=60), None, True),
        ("completed", start - timedelta(seconds=1), NOW, False),
        ("completed", start, None, False), ("paused", start, None, False),
        ("cancelled", start, NOW, False), ("completed", start, start - timedelta(days=1), False),
    ]:
        t = _task(user, store, creator, external_product_id="123456789")
        QuerySet.update(m.OutreachTask.objects.filter(pk=t.pk), status=state,
                        started_at=beginning, finalized_at=end)
        if eligible:
            allowed.append(t.pk)
    assert set(m.active(user, NOW).values_list("pk", flat=True)) == set(allowed)


def test_shared_product_separate_windows(monkeypatch):
    ongoing, finished = task(), task(2)
    finished.status = m.OutreachTask.Status.COMPLETED
    finished.finalized_at = NOW - timedelta(hours=1)
    active = Mock()
    active.filter.return_value = [ongoing, finished]
    monkeypatch.setattr(m, "active", lambda *_: active)
    rows = [(finished.finalized_at, "a"), (NOW, "b")]
    collect = Mock(return_value=(rows, True, None))
    monkeypatch.setattr(m, "collect", collect)
    monkeypatch.setattr(m, "fetcher", Mock(return_value=SimpleNamespace(binding="auth")))
    monkeypatch.setattr(m, "publish", Mock())
    saved = {}
    m.refresh_product(ongoing, Mock(), NOW, saved, 2, "p", [ongoing, finished])
    collect.assert_called_once()
    assert saved[m.key(ongoing)]["report"]["people"] == "2"
    assert saved[m.key(finished)]["report"]["people"] == "1"


def test_recovery_precedes_routine_without_repeating_finished_reports():
    routine, sibling, missing, done = [task(i) for i in range(4)]
    routine.external_product_id = "other"
    done.status, done.finalized_at = m.OutreachTask.Status.COMPLETED, NOW
    saved = {m.key(t): m.aggregate(t, [], NOW - timedelta(hours=1)) for t in (routine, sibling)}
    saved[m.key(done)] = m.aggregate(done, [], NOW)
    groups = m.due_groups([routine, sibling, missing, done], saved, NOW)
    assert list(groups) == [(2, "p"), (2, "other")]
    assert groups[2, "p"] == [sibling, missing]


def test_prior_verified_report_does_not_block_sibling(monkeypatch):
    current, completed = task(), task(2)
    completed.status, completed.finalized_at = m.OutreachTask.Status.COMPLETED, NOW
    previous = m.aggregate(current, [(current.started_at, "a")], NOW - timedelta(hours=1))
    saved = {m.key(current): previous}
    active = Mock()
    active.filter.return_value = [current, completed]
    monkeypatch.setattr(m, "active", lambda *_: active)
    monkeypatch.setattr(m, "collect", Mock(return_value=([(NOW, "b")], False, "MISSING_PRODUCT_ID")))
    monkeypatch.setattr(m, "fetcher", Mock(return_value=SimpleNamespace(binding="auth")))
    monkeypatch.setattr(m, "publish", Mock())
    updated, _, complete, reason = m.refresh_product(current, Mock(), NOW, saved, 2, "p", [current, completed])
    assert not complete and reason == "MISSING_PRODUCT_ID" and updated == [2]
    assert saved[m.key(current)] is previous
    assert saved[m.key(completed)]["report"]["people"] == "至少 1"
    assert m.due(completed, saved, NOW)


def test_verify_pages():
    item = dict(id="1", creator=dict(creator_open_id="a"), product=dict(id="p"),
                create_time=int(NOW.timestamp()), status="REJECT_CANCELLED")
    page = dict(sample_applications=[item, item], total_count=1)
    assert m.collect(lambda _: page, "p", NOW) == ([(NOW, "a")], True, None)
    partial = m.aggregate(task(), [(NOW, "a")], NOW, False)["report"]
    assert "未核实" in partial["lines"] and "≥1" in partial["lines"]
    assert partial["people"] == "至少 1"
    for count in [2, None, -1]:
        with pytest.raises(ValueError):
            m.collect(lambda _: dict(page, total_count=count), "p", NOW)


@pytest.mark.parametrize("field,reason", [
    ("id", "MISSING_APPLICATION_ID"), ("create_time", "INVALID_CREATE_TIME"),
    ("product", "MISSING_PRODUCT_ID"), ("creator", "MISSING_CREATOR_ID"),
])
def test_missing_field_keeps_verified_rows(field, reason):
    item = dict(id="1", creator=dict(creator_open_id="a"), product=dict(id="p"),
                create_time=int(NOW.timestamp()))
    bad = dict(item, id="2")
    del bad[field]
    page = dict(sample_applications=[item, bad], total_count=2)
    assert m.collect(lambda _: page, "p", NOW) == ([(NOW, "a")], False, reason)
    assert m.aggregate(task(), [], NOW, False)["report"]["people"] == "未核实"
    with pytest.raises(ValueError):
        m.collect(lambda _: page, "wrong", NOW)


def test_one_product_and_recheck(monkeypatch):
    run = mock_logs(monkeypatch)
    first, second = task(), task(2)
    eligible = Mock()
    eligible.filter.return_value = [second]
    monkeypatch.setattr(m, "active", Mock(side_effect=[[first, second], eligible]))
    fetcher = Mock(return_value=lambda _: dict(sample_applications=[], total_count=0))
    fetcher.return_value.binding = "auth"
    monkeypatch.setattr(m, "fetcher", fetcher)
    monkeypatch.setattr(m, "publish", Mock())
    client = Mock()
    client.exists.return_value = False
    saved = {}
    assert m.refresh(first, client, NOW, saved) == "updated=[2]"
    assert list(saved) == ["1:2"]
    assert (run.status, run.updated_count, run.skipped_count) == ("success", 1, 1)
    fetcher.assert_called_once()
    monkeypatch.setattr(m, "active", lambda *_: [first, second])
    client.set.return_value = False
    assert m.refresh(first, client, NOW, saved) == "idle"
    fetcher.assert_called_once()


def mock_logs(monkeypatch):
    run = Mock(masked_log={})
    monkeypatch.setattr(m, "job_for", lambda *_: SimpleNamespace(pk=4, is_enabled=True, schedule_type="cron"))
    monkeypatch.setattr(m.SyncRun.objects, "get_or_create", Mock(return_value=(run, True)))
    monkeypatch.setattr(m.SyncJob.objects, "filter", Mock())
    return run


def test_evening_refresh_after_morning():
    t = task()
    saved = {m.key(t): m.aggregate(t, [], NOW.replace(hour=10))}
    assert m.due(t, saved, NOW)
    assert not m.due(t, saved, NOW.replace(hour=15))


def test_failed_and_duplicate_log(monkeypatch):
    run = mock_logs(monkeypatch)
    client = Mock()
    client.exists.return_value = False
    t = task()
    monkeypatch.setattr(m, "active", lambda *_: [t])
    fetch = Mock(side_effect=ValueError("private"))
    monkeypatch.setattr(m, "fetcher", fetch)
    with pytest.raises(m.CommandError):
        m.refresh(t, client, NOW, {})
    assert run.status == "failed" and "private" not in run.masked_error_message
    m.SyncRun.objects.get_or_create.return_value = run, False
    assert m.refresh(t, client, NOW, {}) == "idle"
    fetch.assert_called_once()
