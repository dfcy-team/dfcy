import importlib.util
import sys
from datetime import timedelta
from pathlib import Path, PurePosixPath

import pytest


CONTROL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONTROL))
try:
    spec = importlib.util.spec_from_file_location("outreach_pilot_review", CONTROL / "schedule_outreach_cycle_pilot_review.py")
    review = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(review)
finally:
    sys.path.remove(str(CONTROL))


def test_one_timer_at_day_seven_without_early_fractional_second():
    completed = review.parse_completed_at("2026-11-30T15:31:33.710218+08:00")
    service, timer = review.render_units(completed, PurePosixPath("/opt/release/pilot/schedule.py"))
    assert "OnCalendar=2026-12-07 15:31:34 Asia/Shanghai" in timer
    assert timer.count("OnCalendar=") == 1
    assert "Persistent=true" in timer
    assert "--run --expected-completed-at 2026-11-30T07:31:33.710218+00:00" in service


def test_past_due_registration_cannot_create_service_files(monkeypatch, tmp_path):
    monkeypatch.setattr(review, "STAMP_PATH", tmp_path)
    completed = review.parse_completed_at("2026-11-30T15:31:33.710218+08:00")
    with pytest.raises(ValueError, match="Past-due"):
        review.register(tmp_path, completed, completed + timedelta(days=8))
    assert not list(tmp_path.iterdir())


def test_unactivated_pilot_cannot_register(monkeypatch, tmp_path):
    monkeypatch.setattr(review.activation, "STAGE", tmp_path)
    with pytest.raises(ValueError, match="not been activated"):
        review.require_active()
