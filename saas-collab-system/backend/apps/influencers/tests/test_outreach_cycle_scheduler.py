from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.influencers import outreach_cycle_scheduler as scheduler
from apps.influencers.management.commands.capture_outreach_cycle_samples import OutreachCycleRateLimited


def test_enrollment_rejects_duplicate_task_and_unbounded_lists():
    assert scheduler.pilot_entries("1:2:3, 1:4:5") == ((1, 2, 3), (1, 4, 5))
    for invalid in ("1:2:3,1:2:4", "1:0:3", "1:2", ",".join(f"1:{i}:2" for i in range(1, 22))):
        with pytest.raises(ValueError):
            scheduler.pilot_entries(invalid)


def test_rate_limit_pauses_other_enrolled_stores(monkeypatch):
    shared = Mock()
    cooldown = set()
    shared.exists.side_effect = lambda key: key in cooldown
    shared.set.side_effect = lambda key, *args, **kwargs: cooldown.add(key)
    tasks = Mock()
    tasks.filter.return_value.first.return_value = SimpleNamespace()
    monkeypatch.setattr(scheduler, "OutreachTask", SimpleNamespace(objects=tasks))
    monkeypatch.setattr(scheduler, "_due", lambda task, now: True)
    command = Mock(side_effect=OutreachCycleRateLimited(1234))
    monkeypatch.setattr(scheduler, "call_command", command)
    entries = ((1, 2, 3), (1, 4, 5))
    now = datetime.fromisoformat("2026-11-20T01:00:00+00:00")

    assert scheduler.run_one_due_capture(entries, redis_client=shared, now=now)["status"] == "rate_limited"
    shared.set.assert_called_once_with(scheduler.KEY + "cooldown", "1", ex=1234)
    assert scheduler.run_one_due_capture(entries, redis_client=shared, now=now)["status"] == "cooldown"
    command.assert_called_once()
    shared.lock.return_value.release.assert_called_once()


def test_busy_lock_does_not_issue_provider_requests(monkeypatch):
    shared = Mock()
    shared.exists.return_value = False
    shared.lock.return_value.acquire.return_value = False
    command = Mock()
    monkeypatch.setattr(scheduler, "call_command", command)
    assert scheduler.run_one_due_capture(((1, 2, 3),), redis_client=shared, now=None) == {"status": "busy"}
    command.assert_not_called()
def test_capture_diagnostic_exposes_only_allowlisted_metadata():
    from apps.influencers.management.commands.capture_outreach_cycle_samples import OutreachCycleCaptureFailed

    known = OutreachCycleCaptureFailed(
        ValueError("Missing or invalid sample application create_time"), platform_code=0, http_status=200,
    )
    assert known.reason == "Missing or invalid sample application create_time"
    assert known.http_status == 200
    assert known.platform_code == "0"
    unknown = OutreachCycleCaptureFailed(ValueError("private provider payload"), platform_code="opaque", http_status=502)
    assert (unknown.reason, unknown.platform_code, unknown.http_status) == ("ValueError", None, 502)
