import unittest
from decimal import Decimal as D

from apps.supply_chain.decision_projection import (
    allocate_payable_plan,
    effective_delta,
    new_delta,
    project_shipment_balance,
)


def row(key, kind="short", amount="10", short="15", over="0", line=1):
    return {"key": key, "type": kind, "amount": amount,
            "shipment_line_id": line, "line_short_capacity": short,
            "line_over_capacity": over}


class ReceiptDecisionProjectionTests(unittest.TestCase):
    def test_exact_receipts_have_no_adjustment_capacity(self):
        self.assertEqual(allocate_payable_plan([row('line:1', amount="10", short="0"),
                                                row('line:2', kind='over', amount="10", short="0")],
                                               "wrong_item_net_settlement", []),
                         {'line:1': D("0"), 'line:2': D("0")})
        self.assertEqual(allocate_payable_plan([row('line:1', amount='10', short='0')],
                                               'wrong_item_net_settlement', []), {'line:1': D('0')})

    def test_shortage_is_bounded_by_remaining_capacity(self):
        self.assertEqual(allocate_payable_plan([row(1, amount="95", short="5")],
                                               "wrong_item_net_settlement", []),
                         {1: D("-5")})

    def test_unselected_active_shortage_reduces_capacity(self):
        self.assertEqual(allocate_payable_plan([row(2, amount="10", short="15")],
                                               "wrong_item_net_settlement",
                                               [{"shipment_line_id": 1, "delta": "-10"}]),
                         {2: D("-5")})

    def test_selected_rows_allocate_stably(self):
        self.assertEqual(allocate_payable_plan([row(2, amount="10"), row(1, amount="10")],
                                               "wrong_item_net_settlement", []),
                         {2: D("-5"), 1: D("-10")})

    def test_stale_active_adjustment_conflicts(self):
        with self.assertRaises(ValueError):
            allocate_payable_plan([row(2, amount="1", short="5")],
                                  "wrong_item_net_settlement",
                                  [{"shipment_line_id": 1, "delta": "-10"}])

    def test_pending_review_does_not_reverse_or_validate(self):
        self.assertEqual(allocate_payable_plan([row(1, short="-1")], "pending_review",
                                               [{"shipment_line_id": 1, "delta": "-99"}]),
                         {1: D("0")})

    def test_extra_row_uses_positive_increment(self):
        extra = {"key": 'extra:8', "type": "over", "amount": "7.5", "payable_increment": "3.25"}
        self.assertEqual(allocate_payable_plan([extra], "wrong_item_net_settlement", []),
                         {'extra:8': D("3.25")})

    def test_nonfinite_and_negative_input_rejected(self):
        with self.assertRaises(ValueError):
            allocate_payable_plan([row(1, amount="NaN")], "wrong_item_net_settlement", [])
        with self.assertRaises(ValueError):
            allocate_payable_plan([row(1, short="-1")], "wrong_item_net_settlement", [])

    def test_legacy_delta_behavior_and_wrapper_override(self):
        self.assertEqual(new_delta({"type": "short", "amount": "4"},
                                   "wrong_item_net_settlement"), D("-4"))
        self.assertEqual(new_delta({"type": "short", "amount": "4",
                                    "planned_payable_delta": "-1.5"},
                                   "wrong_item_net_settlement"), D("-1.5"))
        self.assertEqual(new_delta({"type": "short", "amount": "4"}, "pending_review"), D("0"))

    def test_legacy_reversal_compatibility(self):
        class Decision:
            source_snapshot = {"type": "short", "amount": "5"}
            payable_delta = "0"
            option = "wrong_item_net_settlement"
            reverses_id = None
            reverses = None
        self.assertEqual(effective_delta(Decision()), D("-5"))
        Decision.reverses_id = 1
        Decision.reverses = type("Original", (), {"option": "wrong_item_net_settlement"})()
        self.assertEqual(effective_delta(Decision()), D("5"))

    def test_balance_floor_and_reverse_restores_due_not_invoice(self):
        p = project_shipment_balance("10", "-20", "20", "0", "0")
        self.assertEqual((p["due_before"], p["due_after"], p["prepaid"]),
                         (D("0"), D("10"), D("0")))

    def test_paid_and_applied_amounts_reduce_remaining(self):
        p = project_shipment_balance("10", "-20", "20", "7", "2")
        self.assertEqual(p["remaining"], D("1"))

    def test_independent_shipment_floors(self):
        left = project_shipment_balance("10", "-20", "0", "0", "0")
        right = project_shipment_balance("10", "0", "0", "0", "0")
        self.assertEqual(left["due_after"] + right["due_after"], D("10"))

    def test_invalid_balance_inputs_rejected(self):
        with self.assertRaises(ValueError):
            project_shipment_balance(None, 0, 0, 0, 0)
        with self.assertRaises(ValueError):
            project_shipment_balance("Infinity", 0, 0, 0, 0)


if __name__ == "__main__":
    unittest.main()
