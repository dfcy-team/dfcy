import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


CONTROL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CONTROL))
try:
    spec = importlib.util.spec_from_file_location(
        "outreach_pilot_preflight", CONTROL / "preflight_outreach_cycle_pilot.py",
    )
    preflight = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preflight)
finally:
    sys.path.remove(str(CONTROL))


NOW = datetime(2026, 12, 4, 13, tzinfo=timezone.utc)


def receipt(finished):
    return {
        "status": "success", "format": "simple-sql-backup.v1", "export_exit_code": 0,
        "remote_size_confirmed": True, "compressed_bytes": 1000,
        "completed_at": finished.isoformat(), "run_id": "20261204t123000z-1234567890abcdef",
    }


def test_requires_successful_verified_remote_backup():
    fresh = receipt(NOW - timedelta(minutes=30))
    assert preflight.check_backup(fresh, NOW)["remote_size_confirmed"]
    with pytest.raises(ValueError, match="verified remote"):
        preflight.check_backup({**fresh, "remote_size_confirmed": False}, NOW)


@pytest.mark.parametrize("age", [timedelta(hours=5), timedelta(days=1), timedelta(minutes=-1)])
def test_stale_or_future_receipt_is_not_activation_authority(age):
    with pytest.raises(ValueError, match="fresh same-day"):
        preflight.check_backup(receipt(NOW - age), NOW)


def test_rejects_an_unreviewed_frontend_index():
    with pytest.raises(ValueError, match="reviewed hotfix state"):
        preflight.check_import_map(b"<html></html>")
