from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from rest_framework.exceptions import ValidationError

from apps.lazada_flash import lazada_views as api


class RulesTests(TestCase):
    def test_defaults_and_bad_inputs(self):
        row = api.LazadaRule(hours=[0, 6, 12, 18])
        defaults = api.RuleFields(row).data
        self.assertEqual(defaults, dict(discount_percent=5, stock=5, hours=[0, 6, 12, 18], version=0, run_count=4))
        for invalid in (dict(stock=0), dict(discount_percent=100), dict(hours=[]), dict(hours=[6, 6]), dict(hours=[3])):
            self.assertFalse(api.RuleFields(data={**defaults, **invalid}).is_valid())

    def test_save_requires_configure_scope(self):
        with patch.object(api, "visible_stores") as scope:
            scope.side_effect = [Mock(), ValidationError("denied")]
            with self.assertRaises(ValidationError):
                api.lazada_store("user", 1, lock=True)
            scope.assert_called_with("user", "configure")

    def test_save_and_stale_update(self):
        data = dict(version=0, discount_percent=5, stock=5, hours=[18, 6])
        req = SimpleNamespace(user=Mock(), data=data)
        rule = api.LazadaRule(hours=[0])
        with patch.object(api, "lazada_store") as store, patch.object(api, "rule_for", return_value=rule), \
                patch.object(api, "audit") as audit, patch.object(rule, "save") as save:
            put = api.LazadaRules.put.__wrapped__
            result = put(api.LazadaRules(), req, 7)
            store.assert_called_once_with(req.user, 7, lock=True)
            self.assertEqual(result.data["data"], {**data, "version": 1, "hours": [6, 18], "run_count": 4})
            self.assertEqual(put(api.LazadaRules(), req, 7).status_code, 409)
            save.assert_called_once()
            audit.assert_called_once()

    def test_slot_boundaries_pause_and_partial_overlap(self):
        def at(h):
            return datetime(2026, 12, 24, h)
        acts = [(at(6), at(12), "SUSPEND", "a"), (at(12), at(18), "NOT_START", "b"),
                (at(19), at(23), "NOT_START", "c")]
        slots = api.preview_slots(at(1), at(1).date(), [0, 6, 12, 18], acts)
        self.assertEqual([s["action"] for s in slots], ["past", "review", "check", "conflict"])
        self.assertEqual(slots[-1]["end"], "2026-12-25 00:00:00")
        self.assertEqual(api.preview_slots(at(1), at(1).date(), [6], [acts[1]])[0]["action"], "ready")

    def test_paginate_and_reject_incomplete_data(self):
        client = Mock()
        def result(total, *ids):
            return {"success": True, "data": {"total": total, "data_list": [
                dict(id=i, period_start_time="2026-12-24 12:00:00", period_end_time="2026-12-24 18:00:00",
                     status="NOT_START") for i in ids]}}
        client._request.side_effect = [result(2, 1), result(2, 2), result(0), result(0)]
        self.assertEqual(len(list(api.scheduled_activities(client))), 2)
        self.assertEqual(client._request.call_args_list[1].args[1]["cur_page"], "2")
        client._request.side_effect = [result(2, 1), result(2, 1)]
        with self.assertRaises(ValueError):
            list(api.scheduled_activities(client))


def test_nearest_preserves_paused_slot_across_midnight():
    now = datetime(2026, 12, 21, 12)
    busy = [(datetime(2026, 12, 21, 18), datetime(2026, 12, 22), "SUSPEND", "1"),
            (datetime(2026, 12, 22), datetime(2026, 12, 22, 6), "NOT_START", "2")]
    slots = api.nearest_slots(now, [0, 6, 12, 18], busy)
    assert slots[3]["start"] == "2026-12-21 18:00:00"
    assert slots[3]["end"] == "2026-12-22 00:00:00"
    assert slots[3]["recommended"] and slots[3]["action"] == "review"
    assert slots[3]["activity_ids"] == ["1"]
    assert slots[2]["action"] == "past"
    assert sum(bool(s.get("recommended")) for s in slots) == 1


def test_nearest_today_and_year_boundary():
    now = datetime(2026, 12, 21, 13)
    assert api.nearest_slots(now, [18], [])[0]["start"] == "2026-12-21 18:00:00"
    assert api.nearest_slots(datetime(2026, 12, 31, 23), [6], [])[0]["start"] == "2027-01-01 06:00:00"
