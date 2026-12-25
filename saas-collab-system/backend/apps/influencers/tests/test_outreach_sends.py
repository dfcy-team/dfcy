from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from apps.influencers.outreach_sends import refresh, send_counts, sent_success


@pytest.mark.parametrize("raw,expected", [
    ("5*50", 250), ("4*50", 200), ("7*50", 350), ("10*50", 500), ("0*50", 0),
    ("2 × 50", 100), (0, 0), ("8", 8), ("", None), (None, None), ("5*", None),
])
def test_uses_actual_not_quota(raw, expected):
    assert sent_success({"建联次数": "500", "发送成功次数": raw}) == expected


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "send.sqlite3"
    monkeypatch.setenv("OUTREACH_SEND_DB", str(path))
    task = SimpleNamespace(is_deleted=False, tenant_id=1, pk=705, task_no="DRJL480537",
                           store_id=4, external_product_id="1737939050781115551",
                           status="in_progress", finalized_at=None,
                           started_at=datetime(2026, 12, 14, 17, tzinfo=timezone.utc))
    rows = [(0, "a", "{}"), (1, "b", "{}")]
    summary = [(705, 4, task.task_no, task.external_product_id, "2026-12-15", "", None, 8, 0, 1)]
    return path, task, rows, summary


def test_replay_and_incomplete(ledger):
    path, task, rows, summary = ledger
    assert send_counts(task) is None
    for _ in range(2):
        refresh(path, rows, summary, (1, "2026-12-18"))
    with pytest.raises(ValueError):
        refresh(path, rows[:1], summary, (1, "2026-12-19"))
    with pytest.raises(ValueError):
        refresh(path, rows, summary, (1, "2026-12-17"))
    assert send_counts(task)["total"] == 8
    assert send_counts(task)["invite"] is None


@pytest.mark.parametrize("field,value", [("tenant_id", 2), ("store_id", 5), ("external_product_id", "other"),
                                         ("status", "completed"), ("is_deleted", True)])
def test_isolation(ledger, field, value):
    path, task, rows, summary = ledger
    refresh(path, rows, summary, (1, "2026-12-18"))
    setattr(task, field, value)
    assert send_counts(task) is None


def test_zero_and_unknown(ledger):
    path, task, rows, summary = ledger
    for value in (0, None):
        refresh(path, rows, [(*summary[0][:6], None, value, 1, 0)], (1, "2026-12-18"))
        assert send_counts(task)["total"] == value


@pytest.mark.parametrize("state", ["in_progress", "paused", "cancelled", "completed"])
def test_window_preserves_actual_dates_and_status(ledger, state):
    import sqlite3

    path, task, rows, summary = ledger
    task.started_at = datetime(2026, 10, 20, tzinfo=timezone.utc)
    task.status = state
    finish = ""
    if state in ("completed", "cancelled"):
        task.finalized_at = datetime(2026, 12, 15, tzinfo=timezone.utc)
        finish = "2026-12-15"
    scoped = (*summary[0][:4], "2026-11-01", "2026-12-15", *summary[0][6:])
    refresh(path, rows, [scoped], (1, "2026-12-22"))
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=2")
        db.execute("CREATE TABLE windows(tenant,task,state,task_start,task_finish,captured)")
        db.execute("INSERT INTO windows VALUES (1,705,?,'2026-10-20',?,'2026-12-15')", (state, finish))
    counts = send_counts(task)
    assert counts["total"] == 8 and counts["window_start"] == "2026-11-01"
    assert counts["captured"] == "2026-12-15"
    task.status = {"paused": "in_progress", "in_progress": "paused",
                   "completed": "cancelled", "cancelled": "completed"}[state]
    assert send_counts(task) is None
