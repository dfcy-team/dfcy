from pathlib import Path
from runpy import run_path
from unittest.mock import Mock

import pytest

execute = run_path(str(Path(__file__).resolve().parents[2] / "rpa-agent/agents/lazada_flash_execution.py"))["execute"]
slot = dict(action="ready", start="2026-12-24 12:00:00", end="2026-12-24 18:00:00", activity_ids=[])
rows = [dict(item_id=1, sku_id=i, price="9.60", sku_quantity=5) for i in range(292)]
detail = dict(id="9", status="NOT_START", period_start_time=slot["start"],
              period_end_time=slot["end"], sku_model_list=rows)


def test_submit_timeout_readback_once():
    port = Mock()
    port.current_slot.return_value = slot
    port.prepare.return_value = rows
    port.submit.side_effect = TimeoutError
    port.identify_created.return_value = "9"
    port.detail.return_value = detail
    assert execute(port, slot, rows) == "verified"
    port.submit.assert_called_once()
    port.pause.assert_not_called()


def test_activation_failure_pauses_and_checks():
    port = Mock()
    paused = dict(slot, action="review", activity_ids=["9"])
    port.current_slot.return_value = paused
    with pytest.raises(ValueError):
        execute(port, paused, rows)
    port.activate.assert_not_called()
    port.prepare.side_effect = TimeoutError
    port.detail.side_effect = [detail, dict(detail, status="SUSPEND")]
    port.absent_from_active_lists.return_value = True
    assert execute(port, paused, rows, confirm_resume=True) == "failed_suspended"
    port.pause.assert_called_once_with("9")
    port.submit.assert_not_called()


def test_one_sku_replacement_is_failure():
    port = Mock()
    edit = dict(slot, action="check", activity_ids=["9"])
    port.current_slot.return_value = edit
    port.prepare.return_value = rows
    port.detail.side_effect = [dict(detail, sku_model_list=rows[:1]), dict(detail, status="SUSPEND")]
    port.absent_from_active_lists.return_value = False
    assert execute(port, edit, rows) == "manual_required"
    port.pause.assert_called_once_with("9")


def test_edit_guard_change_does_not_pause():
    port = Mock()
    edit = dict(slot, action="check", activity_ids=["9"])
    port.current_slot.return_value = edit
    port.prepare.return_value = rows
    port.before_submit.side_effect = ValueError
    assert execute(port, edit, rows) == "manual_required"
    port.submit.assert_not_called()
    port.pause.assert_not_called()


def test_ambiguous_create_never_pauses_unrelated_activity():
    port = Mock()
    port.current_slot.return_value = slot
    port.prepare.return_value = rows
    port.submit.side_effect = TimeoutError
    port.identify_created.return_value = None
    assert execute(port, slot, rows) == "manual_required"
    port.submit.assert_called_once()
    port.pause.assert_not_called()
